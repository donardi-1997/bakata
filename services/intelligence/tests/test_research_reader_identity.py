from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import Mock,patch

from intelligence import research_reader_identity as reader

NOW=datetime(2026,12,7,tzinfo=timezone.utc)


def frame(**overrides):
    data={"Version":1,"AccessKeyId":"ASIA"+"A"*16,"SecretAccessKey":"synthetic-key",
          "SessionToken":"synthetic-token","Expiration":(NOW+timedelta(seconds=800)).isoformat()}
    data.update(overrides)
    return json.dumps(data).encode()


class ReaderIdentityTests(unittest.TestCase):
    def test_exact_helper_binding(self):
        args=reader.helper_args()
        self.assertIn(reader.ROLE_ARN,args)
        self.assertIn(reader.ANCHOR,args)
        self.assertIn(reader.PROFILE,args)
        self.assertIn("900",args)
        self.assertNotIn("--no-verify-ssl",args)
        self.assertNotIn("--with-proxy",args)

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
                reader.probe_identity(admit=lambda:False)
            verify.assert_not_called()
            run.assert_not_called()

    def test_exact_probe_redacts_and_closes(self):
        with patch.object(reader,"verify_local"),patch.object(reader.subprocess,"run",return_value=Mock(stdout=frame())) as run,patch.object(reader,"_sts") as sts:
            client=sts.return_value
            client.get_caller_identity.return_value={"Account":reader.ACCOUNT,"Arn":f"arn:aws:sts::{reader.ACCOUNT}:assumed-role/{reader.ROLE}/session"}
            result=reader.probe_identity(admit=lambda:True,clock=lambda:NOW)
            self.assertEqual(result["state"],"reader-authentication-pass")
            self.assertNotIn("synthetic",str(result))
            self.assertEqual(run.call_count,1)
            self.assertEqual(run.call_args.kwargs["env"],reader.ENV)
            client.close.assert_called_once()

    def test_helper_error_no_retry_or_leak(self):
        with patch.object(reader,"verify_local"),patch.object(reader.subprocess,"run",side_effect=RuntimeError("synthetic-sensitive")) as run,patch.object(reader,"_sts") as sts:
            with self.assertRaisesRegex(ValueError,"no retry") as exc:
                reader.probe_identity(admit=lambda:True,clock=lambda:NOW)
            self.assertNotIn("synthetic",str(exc.exception))
            run.assert_called_once()
            sts.assert_not_called()


if __name__=="__main__":
    unittest.main()
