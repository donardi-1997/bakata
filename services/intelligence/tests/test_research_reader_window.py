from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence import research_reader_window as window
from intelligence import research_reader_identity as reader_identity
from intelligence.research_reader_identity import ACCOUNT, ROLE_ARN
from intelligence.research_reader_stop_watchdog import GROUP


def fixture_binding_and_ca():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "bakata-prod-dropi-reader-ca-20261215-g02")])
    now = datetime(2026, 12, 8, tzinfo=timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(12345)
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=300))
            .sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    pin = cert.fingerprint(hashes.SHA256()).hex()
    binding = {"schema": reader_identity.TRUST_SCHEMA, "generation": 2,
               "account": ACCOUNT, "region": reader_identity.REGION,
               "role_arn": ROLE_ARN,
               "anchor_arn": f"arn:aws:rolesanywhere:{reader_identity.REGION}:{ACCOUNT}:trust-anchor/11111111-1111-4111-8111-111111111111",
               "profile_arn": f"arn:aws:rolesanywhere:{reader_identity.REGION}:{ACCOUNT}:profile/22222222-2222-4222-8222-222222222222",
               "ca_sha256": pin, "expected_crl_number": 1}
    return binding, pem


class Control:
    def __init__(self, binding, ca_pem):
        self.binding = binding
        self.ca_pem = ca_pem
        self.profile = False
        self.anchor = False
        self.items = {}
        self.calls = []
        self.fail = None
        self.role = window.CONTROL_ROLE

    def get_caller_identity(self):
        return {"Account": ACCOUNT, "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/{self.role}/offline-test"}

    def get_profile(self, **kwargs):
        assert kwargs == {"profileId": self.binding["profile_arn"].rsplit("/", 1)[1]}
        return {"profile": {"profileArn": self.binding["profile_arn"], "enabled": self.profile,
                            "roleArns": [ROLE_ARN], "durationSeconds": 900}}

    def get_trust_anchor(self, **kwargs):
        assert kwargs == {"trustAnchorId": self.binding["anchor_arn"].rsplit("/", 1)[1]}
        return {"trustAnchor": {"trustAnchorArn": self.binding["anchor_arn"], "enabled": self.anchor,
                                "source": {"sourceType": "CERTIFICATE_BUNDLE",
                                           "sourceData": {"x509CertificateData": self.ca_pem}}}}

    def list_schedules(self, **kwargs):
        assert kwargs == {"GroupName": GROUP, "MaxResults": 100}
        return {"Schedules": [{"Name": name} for name in self.items]}

    def create_schedule(self, **kwargs):
        self.calls.append("create")
        if self.fail == "partial-arm" and self.items:
            raise ValueError("offline failure")
        self.items[kwargs["Name"]] = deepcopy(kwargs)
        return {"ScheduleArn": f"arn:aws:scheduler:us-east-1:{ACCOUNT}:schedule/{GROUP}/{kwargs['Name']}"}

    def get_schedule(self, **kwargs):
        return deepcopy(self.items[kwargs["Name"]])

    def delete_schedule(self, **kwargs):
        self.calls.append("delete")
        del self.items[kwargs["Name"]]
        return {}  # SDK/CLI success need not contain a response body.

    def enable_trust_anchor(self, **kwargs):
        self.calls.append("enable-anchor")
        self.anchor = True

    def enable_profile(self, **kwargs):
        self.calls.append("enable-profile")
        if self.fail == "enable-profile":
            raise ValueError("offline ambiguous enable")
        self.profile = True

    def disable_profile(self, **kwargs):
        self.calls.append("disable-profile")
        if self.fail == "disable-profile":
            raise ValueError("offline disable uncertainty")
        self.profile = False

    def disable_trust_anchor(self, **kwargs):
        self.calls.append("disable-anchor")
        self.anchor = False


class ReaderWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.binding, self.ca_pem = fixture_binding_and_ca()
        self.control = Control(self.binding, self.ca_pem)
        self.now = datetime(2026, 12, 8, 1, 0, 0, tzinfo=timezone.utc)
        self.closed = 0
        self.policy = {"approved": True, "valid_until": int(self.now.timestamp())+3600}
        self.patch = patch.object(window, "read_policy", side_effect=lambda *a, **k: self.policy)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.local_info = {"leaf_serial": "abc", "ca_sha256": self.binding["ca_sha256"],
                           "pair_ok": True, "chain_ok": True}
        self.verify_patch = patch.object(window, "verify_local", return_value=self.local_info)
        self.verify_mock = self.verify_patch.start()
        self.addCleanup(self.verify_patch.stop)

    def close(self):
        self.closed += 1
        return True

    def context(self, **kwargs):
        return window.reader_window(root=self.root, policy_path="/offline/not-installed-policy",
                                    sts=self.control, roles=self.control, scheduler=self.control,
                                    close_egress=kwargs.get("close", self.close), clock=lambda: self.now,
                                    binding=kwargs.get("binding", self.binding))

    def test_binding_captured_in_receipt(self):
        with self.context() as (_, receipt):
            self.assertEqual(receipt["reader_generation"], 2)
            self.assertEqual(receipt["reader_ca_sha256"], self.binding["ca_sha256"])
            self.assertEqual(receipt["reader_binding_sha256"],
                             reader_identity.binding_digest(self.binding))
            self.assertEqual(receipt["reader_leaf_serial"], "abc")

    def test_wrong_pin_blocks_before_arm_or_enable(self):
        self.verify_mock.side_effect = ValueError("Reader CA pin mismatch")
        with self.assertRaisesRegex(ValueError, "pin mismatch"):
            with self.context():
                self.fail("must not admit")
        self.assertEqual(self.control.calls, [])
        self.assertEqual(self.control.items, {})

    def test_rec2_readback_required_before_arm(self):
        # Entry verify must demand the REC-2 readback; when it rejects,
        # nothing is armed or enabled (rejection precedes any SDK call).
        seen = []
        def demanding(*args, **kwargs):
            seen.append(kwargs.get("require_crl_readback"))
            if kwargs.get("require_crl_readback") is not True:
                raise AssertionError("readback fence not demanded")
            raise ValueError("Reader CRL readback receipt required")
        self.verify_mock.side_effect = demanding
        with self.assertRaisesRegex(ValueError, "readback"):
            with self.context():
                self.fail("must not admit")
        self.assertEqual(seen, [True])
        self.assertEqual(self.control.calls, [])
        self.assertEqual(self.control.items, {})
        self.assertFalse(self.control.profile or self.control.anchor)

    def test_rec2_readback_flag_on_every_verify(self):
        with self.context() as (admit, _):
            self.assertTrue(admit())
        self.assertTrue(self.verify_mock.call_args_list)
        for call in self.verify_mock.call_args_list:
            self.assertIs(call.kwargs.get("require_crl_readback"), True)

    def test_retired_binding_blocks_before_enable(self):
        retired = dict(self.binding, profile_arn=reader_identity.RETIRED_PROFILE_ARN)
        with self.assertRaisesRegex(ValueError, "retired"):
            with self.context(binding=retired):
                self.fail("must not admit")
        self.assertEqual(self.control.calls, [])

    def test_local_divergence_blocks_admit_but_finally_disables_captured(self):
        with self.context() as (admit, _):
            self.verify_mock.side_effect = ValueError("Reader key pair mismatch")
            with self.assertRaisesRegex(ValueError, "pair mismatch"):
                admit()
            self.verify_mock.side_effect = None
        self.assertFalse(self.control.profile or self.control.anchor)
        self.assertEqual(self.control.calls[-4:-2], ["disable-profile", "disable-anchor"])

    def test_arm_readback_before_enable_and_finally_close(self):
        with self.context() as (admit, receipt):
            self.assertTrue(admit())
            self.assertEqual((self.control.profile, self.control.anchor), (True, True))
            self.assertEqual(len(self.control.items), 2)
            self.assertEqual(receipt["provider_calls"], 0)
        self.assertEqual(receipt["state"], "reader-disabled-verified")
        self.assertEqual(self.control.calls[:4], ["create", "create", "enable-anchor", "enable-profile"])
        self.assertEqual((self.control.profile, self.control.anchor, self.control.items), (False, False, {}))
        self.assertEqual(self.closed, 1)

    def test_unapproved_policy_never_calls_control(self):
        self.policy = None
        with self.assertRaisesRegex(ValueError, "not approved"):
            with self.context():
                self.fail("must not admit")
        self.assertEqual(self.control.calls, [])

    def test_shared_store_lock_excludes_concurrent_window_before_sdk(self):
        with self.context():
            before = list(self.control.calls)
            with self.assertRaises(BlockingIOError):
                with self.context():
                    self.fail("concurrent entry")
            self.assertEqual(self.control.calls, before)

    def test_reader_writer_and_operator_identities_are_not_control(self):
        for role in ("BakataIntelligenceDropiCatalogReader", "BakataIntelligenceDropiCredentialWriter",
                     "AWSReservedSSO_Operator"):
            self.control.role = role
            with self.subTest(role=role), self.assertRaisesRegex(ValueError, "control identity"):
                with self.context():
                    self.fail("must not admit")
        self.assertEqual(self.control.calls, [])

    def test_partial_arming_never_enables_and_retains_disable_schedule(self):
        self.control.fail = "partial-arm"
        with self.assertRaises(ValueError):
            with self.context():
                self.fail("must not admit")
        self.assertEqual(self.control.calls, ["create", "create"])
        self.assertEqual(len(self.control.items), 1)
        self.assertFalse(self.control.profile or self.control.anchor)

    def test_partial_enable_always_disables_both(self):
        self.control.fail = "enable-profile"
        with self.assertRaises(ValueError):
            with self.context():
                self.fail("must not admit")
        self.assertFalse(self.control.profile or self.control.anchor)
        self.assertEqual(self.control.calls[4:6], ["disable-profile", "disable-anchor"])

    def test_provider_exception_is_not_retried(self):
        with self.assertRaises(TimeoutError):
            with self.context():
                raise TimeoutError("offline task uncertainty")
        self.assertEqual(self.closed, 1)
        self.assertFalse(self.control.profile or self.control.anchor)

    def test_egress_uncertainty_disables_but_retains_watchdog(self):
        with self.assertRaisesRegex(ValueError, "closure uncertain"):
            with self.context(close=lambda: False):
                pass
        self.assertFalse(self.control.profile or self.control.anchor)
        self.assertEqual(len(self.control.items), 2)

    def test_disable_uncertainty_retains_watchdog_and_tries_other_target(self):
        self.control.fail = "disable-profile"
        with self.assertRaisesRegex(ValueError, "closure uncertain"):
            with self.context():
                pass
        self.assertFalse(self.control.anchor)
        self.assertEqual(len(self.control.items), 2)

    def test_expiry_and_policy_revocation_fail_admission(self):
        with self.context() as (admit, _):
            self.policy = None
            with self.assertRaises(ValueError):
                admit()
            self.policy = {"approved": True, "valid_until": int(self.now.timestamp())+3600}
            self.now += timedelta(seconds=271)
            with self.assertRaises(ValueError):
                admit()
        self.assertFalse(self.control.profile or self.control.anchor)

    def test_existing_window_is_never_disabled_by_another_entry(self):
        self.control.profile = True
        with self.assertRaisesRegex(ValueError, "not closed"):
            with self.context():
                pass
        self.assertTrue(self.control.profile)
        self.assertEqual(self.control.calls, [])


if __name__ == "__main__":
    unittest.main()
