from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import Mock,patch

from intelligence import research_reader_identity as reader

NOW=datetime(2026,12,7,tzinfo=timezone.utc)


def fixture_binding(**overrides):
    binding={"schema":reader.TRUST_SCHEMA,"generation":2,"account":reader.ACCOUNT,
             "region":reader.REGION,"role_arn":reader.ROLE_ARN,
             "anchor_arn":f"arn:aws:rolesanywhere:{reader.REGION}:{reader.ACCOUNT}:trust-anchor/11111111-1111-4111-8111-111111111111",
             "profile_arn":f"arn:aws:rolesanywhere:{reader.REGION}:{reader.ACCOUNT}:profile/22222222-2222-4222-8222-222222222222",
             "ca_sha256":"a"*64,"expected_crl_number":1}
    binding.update(overrides)
    return binding


BINDING=fixture_binding()


def frame(**overrides):
    data={"Version":1,"AccessKeyId":"ASIA"+"A"*16,"SecretAccessKey":"synthetic-key",
          "SessionToken":"synthetic-token","Expiration":(NOW+timedelta(seconds=800)).isoformat()}
    data.update(overrides)
    return json.dumps(data).encode()


class ReaderIdentityTests(unittest.TestCase):
    def test_exact_helper_binding(self):
        args=reader.helper_args(BINDING)
        self.assertIn(reader.ROLE_ARN,args)
        self.assertIn(BINDING["anchor_arn"],args)
        self.assertIn(BINDING["profile_arn"],args)
        self.assertIn("900",args)
        self.assertNotIn("--no-verify-ssl",args)
        self.assertNotIn("--with-proxy",args)
        self.assertNotIn(reader.RETIRED_ANCHOR_ARN,args)
        self.assertNotIn(reader.RETIRED_PROFILE_ARN,args)

    def test_binding_pin_mandatory_and_retired_denied(self):
        self.assertEqual(reader.validate_binding(BINDING)["ca_sha256"],"a"*64)
        missing=fixture_binding();del missing["ca_sha256"]
        for bad in (missing,fixture_binding(ca_sha256=""),fixture_binding(ca_sha256="xyz"),
                    fixture_binding(ca_sha256=reader.RETIRED_CA_PIN),
                    fixture_binding(anchor_arn=reader.RETIRED_ANCHOR_ARN),
                    fixture_binding(profile_arn=reader.RETIRED_PROFILE_ARN),
                    fixture_binding(expected_crl_number=None),
                    fixture_binding(generation=0),
                    fixture_binding(extra="unexpected")):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                reader.validate_binding(bad)
        self.assertNotEqual(reader.binding_digest(BINDING),
                            reader.binding_digest(fixture_binding(generation=3)))

    def test_probe_state_missing_tree_is_readonly(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp:
            state=reader.probe_state(dest=Path(temp)/"reader-identity")
            self.assertFalse(state["dest_present"])
            self.assertTrue(all(not item.get("present") for item in state["files"].values()))
            self.assertEqual(state["aws_calls"],0)

    def test_temporary_session_only(self):
        self.assertEqual(reader.parse_session(frame(),NOW)["Version"],1)
        for raw in (frame(Version=True),frame(AccessKeyId="AKIA"+"A"*16),
                    frame(SessionToken=""),frame(Expiration=NOW.isoformat()),
                    frame(Expiration=(NOW+timedelta(seconds=901)).isoformat()),
                    frame(extra="unexpected"),b'{"Version":1,"Version":1}'):
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                reader.parse_session(raw,NOW)

    def test_identity_rejects_writer_and_other_account(self):
        reader.validate_identity({"Account":reader.ACCOUNT,"Arn":f"arn:aws:sts::{reader.ACCOUNT}:assumed-role/{reader.ROLE}/session"})
        for account,role in ((reader.ACCOUNT,"BakataIntelligenceDropiCredentialWriter"),("000000000000",reader.ROLE)):
            with self.assertRaises(ValueError):
                reader.validate_identity({"Account":account,"Arn":f"arn:aws:sts::{account}:assumed-role/{role}/session"})

    def test_gate_blocks_before_helper(self):
        with patch.object(reader,"verify_local") as verify,patch.object(reader.subprocess,"run") as run:
            with self.assertRaises(ValueError):
                reader.probe_identity(admit=lambda:False,binding=BINDING)
            verify.assert_not_called()
            run.assert_not_called()

    def test_exact_probe_redacts_and_closes(self):
        info={"leaf_serial":"abc","ca_sha256":"a"*64}
        with patch.object(reader,"verify_local",return_value=info),patch.object(reader.subprocess,"run",return_value=Mock(stdout=frame())) as run,patch.object(reader,"_sts") as sts:
            client=sts.return_value
            client.get_caller_identity.return_value={"Account":reader.ACCOUNT,"Arn":f"arn:aws:sts::{reader.ACCOUNT}:assumed-role/{reader.ROLE}/session"}
            result=reader.probe_identity(admit=lambda:True,binding=BINDING,clock=lambda:NOW)
            self.assertEqual(result["state"],"reader-authentication-pass")
            self.assertEqual(result["leaf_serial"],"abc")
            self.assertNotIn("synthetic",str(result))
            self.assertEqual(run.call_count,1)
            self.assertEqual(run.call_args.kwargs["env"],reader.ENV)
            self.assertIn(BINDING["anchor_arn"],run.call_args.args[0])
            client.close.assert_called_once()

    def test_rec2_probe_requires_readback_before_helper(self):
        seen=[]
        def demanding(*args,**kwargs):
            seen.append(kwargs.get("require_crl_readback"))
            raise ValueError("Reader CRL readback receipt required")
        with patch.object(reader,"verify_local",side_effect=demanding) as verify,patch.object(reader.subprocess,"run") as run,patch.object(reader,"_sts") as sts:
            with self.assertRaisesRegex(ValueError,"no retry"):
                reader.probe_identity(admit=lambda:True,binding=BINDING,clock=lambda:NOW)
            verify.assert_called_once()
            self.assertEqual(seen,[True])
            run.assert_not_called()
            sts.assert_not_called()

    def test_rec2_readback_schema_constants(self):
        self.assertEqual(reader.READBACK_SCHEMA,"bakata-reader-crl-readback-v1")
        self.assertEqual(reader.READBACK_NAME,"reader-crl-readback.json")
        self.assertEqual(reader.readback_path(dest="/etc/bakata/research/reader-identity"),
                         reader.Path("/etc/bakata/research/reader-crl-readback.json"))

    def test_helper_error_no_retry_or_leak(self):
        with patch.object(reader,"verify_local",return_value={"leaf_serial":"abc","ca_sha256":"a"*64}),patch.object(reader.subprocess,"run",side_effect=RuntimeError("synthetic-sensitive")) as run,patch.object(reader,"_sts") as sts:
            with self.assertRaisesRegex(ValueError,"no retry") as exc:
                reader.probe_identity(admit=lambda:True,binding=BINDING,clock=lambda:NOW)
            self.assertNotIn("synthetic",str(exc.exception))
            run.assert_called_once()
            sts.assert_not_called()


if __name__=="__main__":
    unittest.main()
